from __future__ import annotations

from analysis.research.paired_daily_brier_block_bootstrap import bootstrap_daily_brier_delta


METHOD = {"method_id": "paired-daily-brier-block", "version": "v1", "estimand": "mean_daily_brier_m1_minus_m0"}


def _rows(n=12):
    return [{"trade_date": f"2026-10-{index:02d}", "delta_brier": -0.01 if index % 2 else 0.02, "paired_n": 5} for index in range(1, n + 1)]


def test_date_block_bootstrap_is_reproducible_and_exploratory_only():
    first = bootstrap_daily_brier_delta(_rows(), seed=17, block_days=3, replicates=10_000, method_spec=METHOD)
    second = bootstrap_daily_brier_delta(_rows(), seed=17, block_days=3, replicates=10_000, method_spec=METHOD)

    assert first["status"] == "exploratory_only"
    assert first["inference_status"] == "exploratory_only"
    assert first["report"]["independent_date_n"] == 12
    assert first["report"]["bootstrap_replicates"] == 10_000
    assert first["report"]["report_sha256"] == second["report"]["report_sha256"]


def test_unreviewed_method_is_pending_review_not_confirmed():
    result = bootstrap_daily_brier_delta(_rows(), seed=17, block_days=3, replicates=10_000, method_spec=METHOD, independent_review={"status": "pending"})

    assert result["status"] == "exploratory_only"
    assert result["inference_status"] == "pending_review"
    assert "independent statistical review" in result["report"]["limitations"][0]


def test_short_blocks_or_small_denominator_fail_closed():
    result = bootstrap_daily_brier_delta(_rows(2), seed=17, block_days=2, replicates=100, method_spec=METHOD)

    assert result["status"] == "not_confirmed"
    assert "block_length_must_be_at_least_three_sessions" in result["reason_codes"]
    assert "bootstrap_replicates_below_preregistered_minimum" in result["reason_codes"]
