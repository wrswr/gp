"""Evidence quota regression tests. Fixtures are synthetic and never enter runtime data."""
import copy
import json
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

from analysis.review_evidence import build_review_evidence, has_minimum_support
from webui.services.stock_push_service import StockPushService


class ReviewEvidenceTests(unittest.TestCase):
    def news(self):
        titles = ['签订重大合同建设产线', '回购方案正式启动', '获政策支持并收到补贴', '产品中标轨道交通系统', '利润增长并超预期']
        # Synthetic fixtures model an eligible official disclosure source so
        # they exercise the current source-verification contract rather than
        # the production fail-closed branch for an unidentified source.
        return [dict(title=f'600460 {title}', source='交易所公告', url=f'https://www.cninfo.com.cn/article/{index}',
                     date=date.today().isoformat()) for index, title in enumerate(titles)]

    def bundle(self, news=None):
        return build_review_evidence('600460', collected={'sentiment': {'news': self.news() if news is None else news}})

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
                self.assertTrue(result['items'][0]['exclusion_reasons'])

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
        result = build_review_evidence('600460', scored)
        self.assertEqual(result['valid_count'], 0)
        self.assertEqual(result['items'][0]['direction'], 'conflict')

    def test_one_financial_report_is_one_fact_not_one_per_metric(self):
        collected = {'fundamental': {'financial_reports': {'report_date': date.today().isoformat(),
                     'data_source': '单元测试财报来源', 'source_url': 'https://example.com/financials',
                     'revenue_yoy': 12, 'net_profit_yoy': 21, 'roe': 15, 'cash_flow': 5}}}
        result = build_review_evidence('600460', collected=collected)
        self.assertEqual(result['valid_count'], 1)
        self.assertEqual(result['items'][0]['date_kind'], 'report_period')

    def test_unknown_source_uses_known_link_host_label_for_display(self):
        record = {
            'title': '600460 回购公司股份实施公告',
            'source': 'unknown',
            'url': 'https://data.eastmoney.com/notices/detail/600460/example.html',
            'date': date.today().isoformat(),
        }
        result = build_review_evidence(
            '600460', collected={'sentiment': {'announcements': [record]}}
        )
        self.assertEqual(result['items'][0]['source'], '东方财富')
        # Host-derived attribution improves display only; the item still has
        # to satisfy the usual evidence gates and is not silently upgraded.
        self.assertEqual(result['items'][0]['verification_status'], '公告原文待核')

    def test_high_scores_and_technical_signals_are_not_external_evidence(self):
        scored = {'total_score': 98, 'details': {'technical': {'RSI': 50}, 'volume_health': {'signals': ['主力吸筹', '洗盘']}}}
        result = build_review_evidence('600460', scored)
        self.assertEqual(result['valid_count'], 0)

    def test_saved_bundle_is_rechecked_for_expiry(self):
        result = copy.deepcopy(self.bundle())
        result['items'][0]['date'] = (date.today() - timedelta(days=221)).isoformat()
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

    def test_recommendation_service_rejects_unsupported_and_legacy_records(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            service = StockPushService(root / 'config.json', root / 'state.json')
            candidate = {'code': '600460', 'score': 95, 'risk': 10, 'coverage_pct': 95,
                         'status': 'complete', 'original_filter_passed': True,
                         'score_validation_status': 'validated_oos'}
            missing = service.promote_assessed([candidate], force=True)
            self.assertEqual(missing['slot_count'], 0)
            valid = service.promote_assessed([{**candidate, 'evidence': self.bundle()}], force=True)
            self.assertEqual(valid['slot_count'], 1)
            self.assertEqual(len(service.snapshot()['items']), 1)
            (root / 'state.json').write_text(json.dumps({'slots': [candidate]}), encoding='utf-8')
            self.assertEqual(service.snapshot()['items'], [])


if __name__ == '__main__':
    unittest.main()
