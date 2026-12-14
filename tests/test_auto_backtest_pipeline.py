"""Integration tests for auto_backtest's sqlite-native update_returns and the
strengthened optimizer guard. No network: the local reader is monkeypatched.

2026-07-09 起 recommendations 持久层为 SQLite(backtest_recommendation 表),
测试用 KRONOS_SQLITE_PATH 指向临时库。
"""
from datetime import datetime, timedelta

import pandas as pd
import pytest

import scripts.auto_backtest as ab
from data_store import backtest_recommendation_repo as btr
from data_store import connection as conn_mod
from data_store import daily_market_data_service
from data_store.official_calendar import calendar_rows


@pytest.fixture
def tmp_db(tmp_path, monkeypatch):
    monkeypatch.setenv("KRONOS_SQLITE_PATH", str(tmp_path / "k.sqlite"))
    # 隔离:防止表空时自动种子把本机真实存量 CSV 导进测试库
    monkeypatch.setattr(btr, 'seed_from_legacy_csv_if_empty', lambda csv_path=None: 0)
    conn_mod.reset_for_testing()
    yield tmp_path
    conn_mod.reset_for_testing()


_REC_COLUMNS = [
    'report_date', 'rank', 'code', 'name', 'score', 'chase_risk', 'buy_signals',
    'sell_signals', 'rsi', 'day_change', 'change_3d', 'change_5d', 'sector_score',
    'quant_score', 'tech_score', 'momentum_pattern', 'buy_price',
    'return_1d', 'return_3d', 'return_5d', 'return_10d',
]


def _row(**kw):
    base = {c: (None if c.startswith('return_') else 0) for c in _REC_COLUMNS}
    base.update(name='X', momentum_pattern='[]')
    base.update(kw)
    return base


def _seed(rows):
    btr.upsert_rows(rows)


def _install_qfq_reader(monkeypatch, reader):
    def read(code, begin, end, **kwargs):
        assert kwargs == dict(purpose='historical_research', allow_fetch=False,
                              required_adjustment_mode='qfq', allow_partial=True)
        return reader(code, begin, end), {
            'calendar_coverage_known': True,
            'adjustment_contract': {'adjustment_mode': 'qfq', 'basis_reference_status': 'known'},
        }

    monkeypatch.setattr(daily_market_data_service, 'get_daily', read)


def test_update_returns_recompute_all_next_open(tmp_db, monkeypatch):
    _seed([_row(report_date='2026-03-02', rank=1, code='000001', score=80,
                quant_score=70)])

    def fake_ensure(code, beg, end, **kwargs):
        return pd.DataFrame([
            {'timestamps': '2026-03-02 00:00:00', 'open': 10, 'high': 10, 'low': 10, 'close': 10},
            {'timestamps': '2026-03-03 00:00:00', 'open': 11, 'high': 12, 'low': 10, 'close': 12},  # D1 buy=11
            {'timestamps': '2026-03-04 00:00:00', 'open': 12, 'high': 13, 'low': 11, 'close': 13},
            {'timestamps': '2026-03-05 00:00:00', 'open': 13, 'high': 14, 'low': 12, 'close': 14},  # D3
            {'timestamps': '2026-03-06 00:00:00', 'open': 14, 'high': 15, 'low': 13, 'close': 15},
            {'timestamps': '2026-03-09 00:00:00', 'open': 15, 'high': 16, 'low': 14, 'close': 16},  # D5
        ])
    _install_qfq_reader(monkeypatch, fake_ensure)

    res = ab.update_returns(recompute_all=True, throttle=0)
    assert res['updated'] == 1
    out = btr.load_df()
    assert abs(out.loc[0, 'buy_price'] - 11) < 1e-6
    assert abs(out.loc[0, 'return_1d'] - (12 / 11 - 1) * 100) < 1e-3
    assert abs(out.loc[0, 'return_5d'] - (16 / 11 - 1) * 100) < 1e-3


def test_update_returns_partial_fill_when_window_incomplete(tmp_db, monkeypatch):
    """A recent rec with only 3 forward bars fills 1d/3d but leaves 5d/10d empty."""
    _seed([_row(report_date='2026-03-02', rank=1, code='600197', score=75)])

    def fake_ensure(code, beg, end, **kwargs):
        return pd.DataFrame([
            {'timestamps': '2026-03-03 00:00:00', 'open': 11, 'high': 12, 'low': 10, 'close': 12},
            {'timestamps': '2026-03-04 00:00:00', 'open': 12, 'high': 13, 'low': 11, 'close': 13},
            {'timestamps': '2026-03-05 00:00:00', 'open': 13, 'high': 14, 'low': 12, 'close': 14},
        ])
    _install_qfq_reader(monkeypatch, fake_ensure)

    ab.update_returns(recompute_all=True, throttle=0)
    out = btr.load_df()
    assert pd.notna(out.loc[0, 'return_1d']) and pd.notna(out.loc[0, 'return_3d'])
    assert pd.isna(out.loc[0, 'return_5d']) and pd.isna(out.loc[0, 'return_10d'])


def test_optimizer_refuses_on_stale_data(tmp_db, tmp_path, monkeypatch):
    """Enough total samples, but all old → must refuse instead of mis-tuning."""
    old = (datetime.now() - timedelta(days=90)).strftime('%Y-%m-%d')
    _seed([_row(report_date=old, rank=i, code=f'{i:06d}', score=80 + i % 10,
                quant_score=90, chase_risk=30, rsi=50, return_5d=1.0 + i % 3)
           for i in range(40)])
    monkeypatch.setattr(ab, 'SCORING_RUNTIME_CONFIG', str(tmp_path / "cfg.json"))

    res = ab.optimize_scoring_config(days_back=120, min_samples=30,
                                     recent_days=45, min_recent=12)
    assert res['applied'] is False
    assert res['reason'].startswith('stale_or_insufficient_recent_returns')


def test_update_returns_incremental_fills_missing_10d(tmp_db, monkeypatch):
    """Incremental (non-recompute) must re-touch a row missing only return_10d —
    the case the old `return_5d.isna()` gate skipped.

    report_date 取相对当前的日期(原硬编码 2026-03-02 会随时间漂出 days_back
    窗口,与存储层无关地失败)。"""
    rd = datetime.now() - timedelta(days=40)
    _seed([_row(report_date=rd.strftime('%Y-%m-%d'), rank=1, code='000001', score=80,
                buy_price=10.0, return_1d=0.0, return_3d=20.0, return_5d=40.0, return_10d=None)])

    def fake_ensure(code, beg, end, **kwargs):
        days = [day for day, opened in calendar_rows(beg, end)[0] if opened]
        return pd.DataFrame([
            {'timestamps': pd.Timestamp(day),
             'open': 10 + i, 'high': 10 + i, 'low': 10 + i, 'close': 10 + i}
            for i, day in enumerate(days)
        ])

    _install_qfq_reader(monkeypatch, fake_ensure)

    ab.update_returns(days_back=120, recompute_all=False, throttle=0)
    out = btr.load_df()
    assert pd.notna(out.loc[0, 'return_10d'])  # previously-missing horizon now filled


def test_optimizer_proposes_but_never_applies_in_sample_changes(tmp_db, tmp_path, monkeypatch):
    """In-sample correlations may produce a proposal, never a live config write."""
    rows = []
    for i in range(120):
        d = (datetime.now() - timedelta(days=5)).strftime('%Y-%m-%d')
        q = 50 + (i % 9) * 5            # 50..90; avoid the high-score saturation bucket
        ret = 8.0 - 0.12 * q + (i % 3)  # strong negative quant↔return relationship
        chase = (i % 12) * 8.0
        rows.append(_row(report_date=d, rank=i, code=f'{i:06d}', score=70 + i % 20,
                         quant_score=q, chase_risk=chase, rsi=55, return_5d=ret))
    _seed(rows)
    cfg = tmp_path / "cfg.json"
    monkeypatch.setattr(ab, 'SCORING_RUNTIME_CONFIG', str(cfg))

    res = ab.optimize_scoring_config(days_back=120, min_samples=30,
                                     recent_days=45, min_recent=12)
    assert res['applied'] is False
    assert res['proposal_only'] is True
    assert res['proposal']['status'] == 'research_proposal_only'
    assert res['proposal']['dimension_weights']['quantitative'] < 0.30
    assert 'quant_score' in res['factor_corr_5d']
    assert not any(s in {'chase_risk_neg_corr', 'chase_risk_pos_corr'} for s in res['signals'])
    assert not cfg.exists()


def test_optimizer_does_not_tune_from_six_high_score_rows(tmp_db, tmp_path, monkeypatch):
    """A six-row high-score bucket is below the proposal floor and cannot tune thresholds."""
    report_date = datetime.now().strftime('%Y-%m-%d')
    rows = [
        _row(report_date=report_date, rank=i, code=f'{i:06d}',
             score=90 if i < 6 else 75, return_5d=-5.0 if i < 6 else 5.0)
        for i in range(40)
    ]
    _seed(rows)
    cfg = tmp_path / "cfg.json"
    monkeypatch.setattr(ab, 'SCORING_RUNTIME_CONFIG', str(cfg))

    result = ab.optimize_scoring_config(days_back=120, min_samples=30,
                                        recent_days=45, min_recent=12)
    assert result['applied'] is False
    assert result['reason'] == 'no_optimization_signal'
    assert result['changes'] == []
    assert not cfg.exists()


def test_save_recommendations_replaces_same_day(tmp_db):
    """save_recommendations 走 SQLite:同日重跑 = 整日替换,不产生重复行。"""
    def _stock(code, name, score):
        return {
            'stock_code': code, 'stock_name': name,
            'scoring_result': {'total_score': score, 'scores': {}, 'details': {}},
        }
    ab.save_recommendations([_stock('000001', 'A', 88)], report_date='2026-07-09')
    ab.save_recommendations([_stock('600519', 'B', 90), _stock('000002', 'C', 82)],
                            report_date='2026-07-09')
    out = btr.load_df()
    assert len(out) == 2
    assert set(out['code']) == {'600519', '000002'}
    assert list(out['rank']) == [1, 2]
