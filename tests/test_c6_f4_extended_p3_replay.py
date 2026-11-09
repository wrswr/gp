import math
import struct
import tempfile
import unittest
from pathlib import Path

import numpy as np

from analysis.daily_forecast_service import DailyForecastService
from analysis.quant_contracts import build_kline_input_contract
from scripts.research_c6_f4_extended_p3_replay import (
    b1_point_return,
    cross_sectional_zscores,
    read_series,
)


class ExtendedP3ReplayTests(unittest.TestCase):
    def test_binary_series_applies_calendar_offset_and_rejects_overflow(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "close.day.bin"
            path.write_bytes(struct.pack("<f", 2.0) + struct.pack("<3f", 1.0, 2.0, 3.0))
            series = read_series(path, 6)
            self.assertTrue(np.isnan(series[:2]).all())
            self.assertEqual(series[2:5].tolist(), [1.0, 2.0, 3.0])
            self.assertTrue(math.isnan(series[5]))
            with self.assertRaisesRegex(ValueError, "overruns calendar"):
                read_series(path, 4)

    def test_b1_replay_matches_daily_forecast_service(self):
        closes = [100.0]
        for i in range(20):
            closes.append(closes[-1] * (1 + (0.0015 if i % 3 else -0.002)))
        opens = [x * 0.999 for x in closes]
        highs = [x * 1.01 for x in closes]
        lows = [x * 0.99 for x in closes]
        value = b1_point_return(np.array(opens), np.array(highs), np.array(lows), np.array(closes))
        self.assertIsNotNone(value)
        records = []
        for i, (o, h, l, c) in enumerate(zip(opens, highs, lows, closes)):
            records.append({"date": f"2024-01-{i + 1:02d}", "open": o, "high": h, "low": l, "close": c})
        request_at = "2024-01-22T16:00:00+08:00"
        payload = {
            "code": "TEST", "period": "daily", "purpose": "current_review",
            "source": "unit-test", "price_adjustment": "qfq",
            "request_at": request_at, "received_at": "2024-01-22T16:01:00+08:00",
            "data_as_of": records[-1]["date"], "available": True,
            "data_stale": False, "provisional": False,
            "range_fill_persisted": True, "range_latest_refreshed": True,
            "range_coverage": {
                "timeline_trusted": True, "complete": True,
                "coverage_status": "complete", "persisted": True,
                "latest_refreshed": True, "gap_status": "complete",
            },
            "records": records,
        }
        contract = build_kline_input_contract(payload, request_at=request_at)
        forecast = DailyForecastService().predict(
            {"code": "TEST", "exchange": "SSE", "anchor_date": records[-1]["date"],
             "origin_mode": "prospective", "input_contract": contract,
             "records": records}, "legacy-drift-b1-v1",
            request_id="unit-parity", generated_at="2024-02-01T15:05:00+08:00")
        self.assertAlmostEqual(value, forecast["horizon_results"][0]["point_return"], places=14)
        from data_store.daily_forecast_repo import sha256_json
        self.assertEqual(forecast["input_ref"]["input_hash"], contract["input_hash"])
        identity = {
            "namespace": forecast["schema_version"],
            "request_id": forecast["request_id"],
            "code": forecast["code"],
            "exchange": forecast["exchange"],
            "origin_mode": forecast["origin_mode"],
            "anchor_date": forecast["anchor"]["date"],
            "input_ref": forecast["input_ref"],
            "model_ref": forecast["model_ref"],
            "target_contract": forecast["target_contract"],
        }
        self.assertEqual(forecast["identity_hash"], sha256_json(identity))
        self.assertEqual(forecast["forecast_id"], "dfv1-" + forecast["identity_hash"])

    def test_cross_section_zscore_retains_missing_and_has_zero_mean(self):
        result = cross_sectional_zscores({"a": 1.0, "b": 2.0, "c": 3.0, "d": None})
        self.assertIsNone(result["d"])
        self.assertAlmostEqual(sum(result[k] for k in ("a", "b", "c")), 0.0, places=14)
        self.assertAlmostEqual(np.std([result[k] for k in ("a", "b", "c")], ddof=1), 1.0, places=14)

    def test_flat_cross_section_is_unscorable_not_zero_scores(self):
        self.assertEqual(cross_sectional_zscores({"a": 0.1, "b": 0.1, "c": None}),
                         {"a": None, "b": None, "c": None})


if __name__ == "__main__":
    unittest.main()
