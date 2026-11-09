from datetime import date, timedelta
import unittest

from research.c6_f4_confirmatory_statistics import (
    evaluate_confirmatory_daily_rank_ic,
    holm_adjust_pvalues,
)


def _dates(count: int) -> list[str]:
    start = date(2024, 1, 1)
    return [(start + timedelta(days=offset)).isoformat() for offset in range(count)]


def _metrics(dates: list[str], candidate_value: float = 0.2):
    return {
        horizon: {
            "candidate": {day: candidate_value for day in dates},
            "baseline": {day: 0.0 for day in dates},
        }
        for horizon in ("1", "2", "3")
    }


class C6F4ConfirmatoryStatisticsTests(unittest.TestCase):
    def test_holm_step_down_is_monotone_and_caps_at_one(self):
        result = holm_adjust_pvalues({"1": 0.01, "2": 0.04, "3": 0.03})
        self.assertEqual(result, {"1": 0.03, "2": 0.06, "3": 0.06})
        self.assertEqual(holm_adjust_pvalues({"a": 0.8, "b": 0.9}),
                         {"a": 1.0, "b": 1.0})

    def test_complete_252_session_analysis_is_reproducible_and_never_accepts_effect(self):
        dates = _dates(252)
        first = evaluate_confirmatory_daily_rank_ic(dates, _metrics(dates), seed=412)
        second = evaluate_confirmatory_daily_rank_ic(dates, _metrics(dates), seed=412)
        self.assertEqual(first, second)
        self.assertEqual(first["status"], "exploratory_statistics_only")
        self.assertEqual(first["effect_status"], "not_confirmed")
        self.assertFalse(first["claims_real_lumo_effect"])
        for horizon in ("1", "2", "3"):
            result = first["models"][horizon]
            self.assertEqual(result["statistics_status"], "computed")
            self.assertEqual(result["paired_sessions"], 252)
            self.assertAlmostEqual(result["bootstrap_ci95"][0], 0.2)
            self.assertAlmostEqual(result["bootstrap_ci95"][1], 0.2)
            self.assertGreater(result["holm_adjusted_p_value"], 0)
            self.assertLessEqual(result["holm_adjusted_p_value"], 0.05)
            self.assertEqual(result["replicates"], 10_000)

    def test_missing_candidate_session_stays_visible_and_suppresses_inference(self):
        dates = _dates(252)
        metrics = _metrics(dates)
        metrics["2"]["candidate"].pop(dates[10])
        result = evaluate_confirmatory_daily_rank_ic(dates, metrics, seed=1)
        horizon = result["models"]["2"]
        self.assertEqual(horizon["requested_sessions"], 252)
        self.assertEqual(horizon["paired_sessions"], 251)
        self.assertEqual(horizon["missing_candidate_dates"], [dates[10]])
        self.assertEqual(horizon["statistics_status"],
                         "incomplete_paired_session_denominator")
        self.assertNotIn("holm_adjusted_p_value", horizon)
        for other_horizon in ("1", "3"):
            other = result["models"][other_horizon]
            self.assertEqual(other["statistics_status"],
                             "incomplete_confirmatory_family")
            self.assertNotIn("one_sided_p_value", other)

    def test_less_than_252_sessions_suppresses_confirmation_inference(self):
        dates = _dates(251)
        result = evaluate_confirmatory_daily_rank_ic(dates, _metrics(dates), seed=1)
        self.assertEqual(result["models"]["1"]["statistics_status"],
                         "insufficient_confirmation_sessions")
        self.assertNotIn("one_sided_p_value", result["models"]["1"])

    def test_rejects_unrequested_dates_invalid_rank_ic_and_small_bootstrap(self):
        dates = _dates(252)
        metrics = _metrics(dates)
        metrics["1"]["baseline"]["2025-01-01"] = 0.0
        with self.assertRaisesRegex(ValueError, "baseline_contains_unrequested_date"):
            evaluate_confirmatory_daily_rank_ic(dates, metrics, seed=1)
        metrics = _metrics(dates)
        metrics["1"]["candidate"][dates[0]] = 1.01
        with self.assertRaisesRegex(ValueError, "daily_rank_ic_invalid"):
            evaluate_confirmatory_daily_rank_ic(dates, metrics, seed=1)
        with self.assertRaisesRegex(ValueError, "bootstrap_replicates_below_minimum"):
            evaluate_confirmatory_daily_rank_ic(dates, _metrics(dates), seed=1,
                                                replicates=9999)
        with self.assertRaisesRegex(ValueError, "bootstrap_replicates_limit_exceeded"):
            evaluate_confirmatory_daily_rank_ic(dates, _metrics(dates), seed=1,
                                                replicates=1_000_001)
        with self.assertRaisesRegex(ValueError, "confirmation_session_limit_exceeded"):
            evaluate_confirmatory_daily_rank_ic(_dates(5001), _metrics(_dates(5001)), seed=1)


if __name__ == "__main__":
    unittest.main()
