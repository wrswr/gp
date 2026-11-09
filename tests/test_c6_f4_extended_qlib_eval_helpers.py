import unittest

import pandas as pd

from scripts.research_c6_f4_qlib_extended_eval import (
    OneLabelDataset,
    date_cluster_bootstrap,
    date_cluster_rank_bootstrap,
    rank_score,
    score,
)


class FakeDataset:
    def __init__(self, frame):
        self.frame = frame
        self.segments = {"train": ("2024-01-01", "2024-01-02"),
                         "valid": ("2024-01-03", "2024-01-04"),
                         "test": ("2024-01-05", "2024-01-06")}

    def prepare(self, segment, col_set=None, data_key=None):
        return self.frame


class ExtendedQlibEvalHelperTests(unittest.TestCase):
    def test_one_label_view_keeps_features_and_only_requested_horizon(self):
        index = pd.MultiIndex.from_tuples([("feature", "x"), ("label", "LABEL_H1"),
                                           ("label", "LABEL_H2")])
        columns = pd.MultiIndex.from_tuples([("feature", "x"), ("label", "LABEL_H1"),
                                             ("label", "LABEL_H2")])
        frame = pd.DataFrame([[1.0, 0.1, 0.2], [2.0, 0.3, 0.4]], columns=columns)
        view = OneLabelDataset(FakeDataset(frame), "LABEL_H2")
        self.assertEqual(view.segments, {"train": ("2024-01-01", "2024-01-02"),
                                          "valid": ("2024-01-03", "2024-01-04"),
                                          "test": ("2024-01-05", "2024-01-06")})
        selected = view.prepare("test", col_set=["feature", "label"])
        self.assertEqual(list(selected.columns), [("feature", "x"), ("label", "LABEL_H2")])
        self.assertEqual(selected["label"]["LABEL_H2"].tolist(), [0.2, 0.4])

    def test_score_counts_rows_and_date_rank_correlations(self):
        index = pd.MultiIndex.from_product(
            [pd.date_range("2024-01-01", periods=3), list("abcdefghij")],
            names=["datetime", "instrument"],
        )
        actual = pd.Series(range(30), index=index, dtype=float)
        pred = actual * 0.5
        result = score(pred, actual)
        self.assertEqual(result["n"], 30)
        self.assertEqual(result["rank_ic_sessions"], 3)
        self.assertAlmostEqual(result["mean_daily_spearman_rank_ic"], 1.0)

    def test_date_cluster_bootstrap_is_reproducible_and_uses_sessions(self):
        index = pd.MultiIndex.from_product(
            [pd.date_range("2024-01-01", periods=12), list("abcdefghij")],
            names=["datetime", "instrument"],
        )
        actual = pd.Series(range(120), index=index, dtype=float)
        pred = actual * 0.8
        first = date_cluster_bootstrap(pred, actual, seed=55, replicates=300)
        second = date_cluster_bootstrap(pred, actual, seed=55, replicates=300)
        self.assertEqual(first, second)
        self.assertEqual(first["mae_improvement_vs_zero"]["sessions"], 12)
        self.assertEqual(first["daily_spearman_rank_ic"]["sessions"], 12)
        self.assertEqual(first["mae_improvement_vs_zero"]["replicates"], 300)

    def test_p3_rank_score_avoids_mixing_z_score_and_return_units(self):
        index = pd.MultiIndex.from_product(
            [pd.date_range("2024-01-01", periods=4), list("abcdefghij")],
            names=["datetime", "instrument"],
        )
        actual = pd.Series(range(40), index=index, dtype=float) / 1000.0
        p3_z = actual.groupby(level="datetime").rank(pct=True)
        scored = rank_score(p3_z, actual)
        self.assertEqual(scored["n"], 40)
        self.assertEqual(scored["comparison_scale"], "cross_sectional_rank_only")
        self.assertAlmostEqual(scored["mean_daily_spearman_rank_ic"], 1.0)
        self.assertNotIn("mae", scored)
        self.assertNotIn("directional_accuracy", scored)

    def test_p3_rank_bootstrap_has_no_scale_dependent_metric(self):
        index = pd.MultiIndex.from_product(
            [pd.date_range("2024-01-01", periods=12), list("abcdefghij")],
            names=["datetime", "instrument"],
        )
        actual = pd.Series(range(120), index=index, dtype=float)
        p3_z = actual.groupby(level="datetime").rank(pct=True)
        first = date_cluster_rank_bootstrap(p3_z, actual, seed=73, replicates=300)
        second = date_cluster_rank_bootstrap(p3_z, actual, seed=73, replicates=300)
        self.assertEqual(first, second)
        self.assertEqual(first["sessions"], 12)
        self.assertAlmostEqual(first["mean"], 1.0)
        self.assertNotIn("mae_improvement_vs_zero", first)


if __name__ == "__main__":
    unittest.main()
