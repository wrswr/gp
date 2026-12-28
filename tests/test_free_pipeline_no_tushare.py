"""Acceptance tests verifying Tushare is physically removed and free Baostock pipeline works."""
from __future__ import annotations

import importlib
import re
import unittest
from pathlib import Path

from analysis import market_turnover_gate as gate
from data_store.baostock_daily_basic_adapter import _parse_float, _to_bs_code, _to_ts_code


class TestFreePipelineNoTushare(unittest.TestCase):
    def test_tushare_physically_removed_from_repo_and_requirements(self):
        root = Path(__file__).resolve().parents[1]
        for rel in (
            "data_store/tushare_client.py",
            "data_store/tushare_corporate_action_adapter.py",
            "data_store/tushare_daily_basic_adapter.py",
            "scripts/setup_tushare.py",
            "config/tushare_config.json",
        ):
            self.assertFalse((root / rel).exists(), f"{rel} should be physically deleted")
        with self.assertRaises(ModuleNotFoundError):
            importlib.import_module("data_store.tushare_client")
        for req in ("requirements.txt", "requirements.docker.txt"):
            text = (root / req).read_text(encoding="utf-8")
            self.assertIsNone(re.search(r"(?m)^\s*tushare\b", text, re.IGNORECASE), f"tushare still in {req}")

    def test_baostock_sh_sz_turnover_contract_complete(self):
        snap = gate._status_snapshot(
            source="baostock_sh_sz_index_daily",
            transport_status="success",
            expected_components=["SSE", "SZSE"],
            components={
                "SSE": {"amount": 520_528_463_380.20, "unit": "CNY", "unit_verified": True, "trade_date": "2026-12-28"},
                "SZSE": {"amount": 614_082_722_575.54, "unit": "CNY", "unit_verified": True, "trade_date": "2026-12-28"},
            },
            expected_trade_dates={"2026-12-28": "confirmed"},
        )
        self.assertEqual(snap["data_status"], "complete")
        self.assertTrue(snap["coverage_complete"])
        self.assertAlmostEqual(snap["turnover_trillion"], 1.135)

    def test_baostock_daily_basic_code_helpers(self):
        self.assertEqual(_to_bs_code("600519"), "sh.600519")
        self.assertEqual(_to_bs_code("000538"), "sz.000538")
        self.assertEqual(_to_ts_code("600519"), "600519.SH")
        self.assertEqual(_to_ts_code("000538"), "000538.SZ")
        self.assertAlmostEqual(_parse_float("2.582263"), 2.582263)
        self.assertIsNone(_parse_float(""))


if __name__ == "__main__":
    unittest.main()
