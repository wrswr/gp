"""Regression coverage for low-score legacy passes and current review admission."""
import tempfile
import unittest
from datetime import date
from pathlib import Path

from analysis.review_evidence import VERSION as EVIDENCE_VERSION
from webui.services.stock_push_service import assess_result_row, assess_review_admission, StockPushService


def evidence():
    titles = ['证据一', '证据二', '证据三', '证据四', '证据五']
    return {
        'version': EVIDENCE_VERSION,
        'stock_code': '600460',
        'items': [
            {'id': f'test-{index}', 'title': title, 'counted': True, 'direction': 'support',
             'source': 'test fixture', 'url': f'https://example.com/{index}',
             'date': date.today().isoformat(), 'relation': '测试股票关联证据',
             'category': 'news', 'exclusion_reasons': []}
            for index, title in enumerate(titles)
        ],
    }


class AdmissionTests(unittest.TestCase):
    def candidate(self):
        return dict(code='600460', score=80, risk=30, coverage_pct=90,
                    original_filter_passed=True, status='complete', evidence=evidence(),
                    score_validation_status='validated_oos')

    def test_screenshot_legacy_pass_is_not_current_review_pass(self):
        result = assess_result_row(dict(code='688568', filter_status='通过', score=80.3, rating='A',
                                       decision_score=46.8, risk=62,
                                       coverage='信息65%/技术100%/周期100%', evidence={}))
        self.assertFalse(result['eligible'])
        self.assertTrue(result['checks']['original_filter'])
        self.assertEqual(result['coverage_pct'], 75.5)
        self.assertIn('研判分 46.8 < 门槛 70', result['reasons'])
        self.assertIn('风险分 62 > 上限 60', result['reasons'])
        self.assertIn('支持依据 0/5，至少需要5条', result['reasons'])
        self.assertTrue(any('70/20/10排序分尚未通过独立样本外收益验证' in reason
                            for reason in result['reasons']))
        configured = assess_result_row(dict(code='688568', filter_status='通过', score=80.3,
            decision_score=46.8, risk=62, coverage='信息65%/技术100%/周期100%', evidence={}),
            {'min_decision_score': 85, 'max_risk': 60})
        self.assertIn('研判分 46.8 < 门槛 85', configured['reasons'])

    def test_all_gates_must_pass_even_with_five_supports(self):
        candidate = self.candidate()
        self.assertTrue(assess_review_admission(candidate)['eligible'])
        for changed in ({'score': 46.8}, {'risk': 62}, {'coverage_pct': 59}, {'status': 'incomplete'}, {'original_filter_passed': False}):
            with self.subTest(changed=changed):
                self.assertFalse(assess_review_admission({**candidate, **changed})['eligible'])

    def test_rule_score_cannot_enter_official_board_without_oos_validation(self):
        candidate = self.candidate()
        result = assess_review_admission({**candidate, 'score_validation_status': 'research_only'})
        self.assertFalse(result['eligible'])
        self.assertFalse(result['checks']['score_validation'])
        self.assertEqual(result['score_validation_status'], 'research_only')
        self.assertEqual(result['label'], '研究观察，评分逻辑未完成收益验证')
        self.assertEqual(result['reasons'], [
            '70/20/10排序分尚未通过独立样本外收益验证，仅能作为研究观察，不能进入正式推荐榜'
        ])
        self.assertTrue(assess_review_admission(candidate)['checks']['score_validation'])

    def test_current_custom_thresholds_are_used(self):
        result = assess_review_admission(self.candidate(), {'min_decision_score': 85, 'max_risk': 25})
        self.assertFalse(result['eligible'])
        self.assertEqual(result['thresholds']['min_score'], 85)
        self.assertIn('研判分 80 < 门槛 85', result['reasons'])
        self.assertIn('风险分 30 > 上限 25', result['reasons'])

    def test_nonfinite_and_out_of_range_numbers_fail_closed(self):
        for field in ('score', 'risk', 'coverage_pct'):
            for invalid in (None, float('nan'), float('inf'), -1, 101):
                with self.subTest(field=field, invalid=invalid):
                    self.assertFalse(assess_review_admission({**self.candidate(), field: invalid})['eligible'])

    def test_unknown_coverage_is_not_assumed_complete(self):
        result = assess_result_row(dict(code='600460', filter_status='通过', decision_score=90, risk=20, evidence=evidence()))
        self.assertFalse(result['eligible'])
        self.assertIn('研判覆盖率缺失或无效', result['reasons'])

    def test_recommendation_read_and_write_match_the_shared_policy(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            service = StockPushService(root / 'config.json', root / 'state.json')
            self.assertEqual(service.promote_assessed([self.candidate()], force=True)['slot_count'], 1)
            service.save_config({'min_decision_score': 90})
            self.assertEqual(service.snapshot()['items'], [])
            self.assertEqual(service.snapshot()['admission_hidden_count'], 1)
            self.assertEqual(service.promote_assessed([self.candidate()], force=True)['slot_count'], 0)


if __name__ == '__main__':
    unittest.main()
