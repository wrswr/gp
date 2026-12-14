"""Regression tests for family-specific factor coverage in research ablations."""

import numpy as np
import pandas as pd

from scripts.portfolio51_family_ablation import _market_contexts, _normalize_panel_history, evaluate, report
from scripts import research_portfolio_audit as audit


def _panel():
    rows = []
    for date in ('2026-01-05', '2026-01-06'):
        for i in range(40):
            row = {
                'date': date,
                'code': f'{i:06d}',
                'trend': (i % 2 == 0) if i < 30 else np.nan,
                'return_3d': float(i),
                'return_5d': float(i) + .1,
                'return_20d': float(i) + .2,
                'ma20_deviation': float(i) + .3,
                'atr14_ratio': float(40 - i),
                'log_volatility20': float(40 - i) + .1,
                'excess_return_20d_market_beta': float(i) / 10,
                'return_log_volume_change_corr_20d': float(i) / 100,
                'amihud_20d_cny_inverse': float(40 - i),
                'signed_volume_imbalance_5d': float(i),
                'signed_volume_imbalance_20d': float(i) / 2,
                'return_skewness_20d': float(40 - i),
                'lower_minus_upper_shadow_20d': float(i) / 4,
                'tpo': float(i) / 5 if i >= 9 else np.nan,  # 31-stock TPO cohort
                'vp': float(i) / 7 if i >= 11 else np.nan,  # 29, below minimum
                'net': float(i) / 100,
                'resid': float(i) / 120,
            }
            if date == '2026-01-05' and i == 39:
                # A missing label must not remove a valid signal from the pool.
                row['net'] = row['resid'] = np.nan
            rows.append(row)
    return pd.DataFrame(rows)


def test_missing_disabled_family_does_not_shrink_other_ablation_samples():
    stats = evaluate(_panel())
    candidates = stats[stats.variant == 'candidate']

    assert candidates[candidates.family == 'P0'].eligible_codes.tolist() == [40, 40]
    assert candidates[candidates.family == 'F1'].eligible_codes.tolist() == [40, 40]
    assert candidates[candidates.family == 'F2'].eligible_codes.tolist() == [40, 40]
    assert candidates[candidates.family == 'F4'].eligible_codes.tolist() == [30, 30]
    assert candidates[candidates.family == 'TPO'].eligible_codes.tolist() == [31, 31]
    assert not (candidates.family == 'F3').any()  # 29 stocks cannot form a 30-stock cross-section.


def test_missing_labels_are_reported_after_signal_selection():
    stats = evaluate(_panel())
    p0 = stats[(stats.family == 'P0') & (stats.variant == 'candidate')]
    first_day = p0[p0.date == '2026-01-05'].iloc[0]
    assert first_day.eligible_codes == 40
    assert first_day.slots == 4
    assert first_day.missing_resid_labels == 1

    # The incomplete selected portfolio stays visible in coverage metrics, but
    # cannot enter the candidate-vs-baseline paired return delta.
    f2_delta = stats[(stats.family == 'F2') & (stats.variant == 'delta')]
    assert np.isnan(f2_delta[f2_delta.date == '2026-01-05'].iloc[0].top_net)
    assert np.isnan(f2_delta[f2_delta.date == '2026-01-05'].iloc[0].top_resid)
    assert np.isfinite(f2_delta[f2_delta.date == '2026-01-06'].iloc[0].top_resid)


def test_research_common_cohort_excludes_disabled_tpo_and_f3():
    assert audit.ENABLE_RANGE_PROFILE_STRATEGY_EXPERIMENTS is False
    assert 'tpo' not in audit.COLS
    assert 'vp' not in audit.COLS
    assert len(audit.COLS) == len(audit.FACTORS) == 13


def test_missing_long_or_future_index_context_does_not_drop_signal_date():
    dates = [str(pd.Timestamp('2025-01-01') + pd.Timedelta(days=i))[:10] for i in range(400)]
    market = {
        day: {'open': 100.0, 'high': 102.0, 'low': 99.0, 'close': 101.0 + i * .01}
        for i, day in enumerate(dates)
    }
    # A far-back hole disables F4's long-window regime only. A forward hole
    # withholds the benchmark label only. Neither removes the signal context.
    market.pop(dates[40])
    market.pop(dates[303])
    contexts = _market_contexts(dates, market, dates[300])
    assert 300 in contexts
    benchmark_history, trend, benchmark_return = contexts[300]
    assert benchmark_history is not None
    assert trend is None
    assert benchmark_return is None


def test_contexts_include_requested_tail_and_require_five_full_future_sessions():
    dates = [str(pd.Timestamp('2026-01-01') + pd.Timedelta(days=i))[:10] for i in range(12)]
    market = {
        day: {'open': 100.0 + i, 'high': 102.0 + i, 'low': 99.0 + i, 'close': 101.0 + i}
        for i, day in enumerate(dates)
    }

    contexts = _market_contexts(dates, market, dates[0])

    # A fully present five-session benchmark label is usable.
    assert contexts[0][2] == (market[dates[5]]['close'] / market[dates[1]]['open'] - 1)
    # Near the requested end, partial future windows must not masquerade as a
    # complete five-session label; the signal context itself remains present.
    assert set(contexts) == set(range(len(dates)))
    assert contexts[8][2] is None
    assert contexts[11][2] is None


def test_missing_stock_volume_is_isolated_and_recorded_without_zero_fill():
    history = [
        {
            'date': str(pd.Timestamp('2026-01-01') + pd.Timedelta(days=i))[:10],
            'open': 10.0 + i / 100,
            'high': 10.2 + i / 100,
            'low': 9.9 + i / 100,
            'close': 10.1 + i / 100,
            'volume': 1000.0 + i,
            'amount': 10000.0 + i,
        }
        for i in range(61)
    ]
    missing_volume = [dict(row) for row in history]
    missing_volume[30]['volume'] = None

    rejected, reason = _normalize_panel_history(missing_volume)
    accepted, accepted_reason = _normalize_panel_history(history)

    assert rejected is None
    assert reason == 'volume_missing_or_nonfinite'
    assert accepted_reason is None
    assert len(accepted) == 61
    assert accepted[30]['volume'] == history[30]['volume']


def test_overlapping_market_context_is_identical_across_short_and_long_windows():
    dates = [str(pd.Timestamp('2024-01-01') + pd.Timedelta(days=i))[:10] for i in range(800)]
    market = {
        day: {'open': 100.0, 'high': 102.0, 'low': 99.0, 'close': 90.0 + i * .03}
        for i, day in enumerate(dates)
    }
    long = _market_contexts(dates, market, dates[300])
    short_slice_start = 100
    short_dates = dates[short_slice_start:]
    short = _market_contexts(short_dates, market, dates[500])
    long_by_date = {dates[index]: values for index, values in long.items()}
    short_by_date = {short_dates[index]: values for index, values in short.items()}
    assert dates[500] in long_by_date and dates[500] in short_by_date
    pd.testing.assert_series_equal(
        pd.Series(long_by_date[dates[500]][1:]),
        pd.Series(short_by_date[dates[500]][1:]),
        check_dtype=False,
    )
    assert long_by_date[dates[500]][0] == short_by_date[dates[500]][0]


def test_shorter_replay_window_keeps_same_overlapping_daily_rank_metrics():
    frame = _panel()
    long_stats = evaluate(frame)
    short_stats = evaluate(frame[frame.date == '2026-01-06'])
    keys = ['family', 'variant', 'date']
    long_day = long_stats[long_stats.date == '2026-01-06'].set_index(keys)
    short_day = short_stats.set_index(keys)
    pd.testing.assert_frame_equal(
        long_day[['eligible_codes', 'slots', 'top_net', 'top_resid']],
        short_day[['eligible_codes', 'slots', 'top_net', 'top_resid']],
        check_dtype=False,
    )


def test_report_records_per_family_cohort_and_missing_label_counts(tmp_path):
    output = tmp_path / 'family-report.md'
    created = report(
        _panel(), output=output, start_date='2026-01-05',
        end_date='2026-01-06', source='fixture', job_id='fixture-job',
        panel_diagnostics={'excluded_stock_dates': {'volume_missing_or_nonfinite': 1}},
    )
    text = created.read_text(encoding='utf-8')
    assert '按家族独立取样' in text
    assert '|P0|' in text
    p0_row = next(line for line in text.splitlines() if line.startswith('|P0|'))
    assert '—（基准）' in p0_row
    assert '跳空≥9.5%' in text
    assert '末尾不足5个后续市场交易日' in text
    assert '锚定在请求期末' in text
    assert 'F3|无可用截面' in text
    assert '增量99%区间' in text
    assert '完整标签配对增量' in text
    assert 'volume_missing_or_nonfinite' in text
