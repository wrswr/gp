"""Acceptance tests for Phase-4: Item 8 eligible pool snapshot builder & Item 11 UI boundary note."""
from __future__ import annotations

import sqlite3
import tempfile
import unittest
from pathlib import Path

from analysis.formal_validation_ledger import build_eligible_pool_snapshot


class TestP0Phase4(unittest.TestCase):
    def test_item8_build_eligible_pool_snapshot_deterministic_and_mainboard_only(self):
        tmp = tempfile.NamedTemporaryFile(suffix=".sqlite", delete=False)
        tmp.close()
        db_path = Path(tmp.name)
        try:
            conn = sqlite3.connect(str(db_path))
            conn.execute("CREATE TABLE market_daily (ts_code TEXT, trade_date TEXT, amount REAL)")
            # Insert 20 trading days for:
            # - 600519.SH (mainboard, liquid >= 50M CNY -> eligible)
            # - 000538.SZ (mainboard, liquid >= 50M CNY -> eligible)
            # - 300750.SZ (ChiNext, NOT mainboard -> excluded)
            # - 600111.SH (mainboard, illiquid 10M CNY -> excluded)
            for i in range(1, 21):
                td = f"202612{i:02d}"
                conn.execute("INSERT INTO market_daily VALUES ('600519.SH', ?, 80000.0)", (td,))  # 80,000 千元 = 80M CNY
                conn.execute("INSERT INTO market_daily VALUES ('000538.SZ', ?, 60000.0)", (td,))  # 60M CNY
                conn.execute("INSERT INTO market_daily VALUES ('300750.SZ', ?, 90000.0)", (td,))  # ChiNext
                conn.execute("INSERT INTO market_daily VALUES ('600111.SH', ?, 10000.0)", (td,))  # 10M CNY
            conn.commit()
            conn.close()

            snap1 = build_eligible_pool_snapshot(db_path, as_of_date="2026-12-20", min_pool_size=2)
            snap2 = build_eligible_pool_snapshot(db_path, as_of_date="2026-12-20", min_pool_size=2)
            self.assertTrue(snap1["ok"])
            self.assertEqual(snap1["codes"], ["000538", "600519"])
            self.assertEqual(snap1["pool_sha256"], snap2["pool_sha256"])

            # Higher min_pool_size -> ok=False
            snap_fail = build_eligible_pool_snapshot(db_path, as_of_date="2026-12-20", min_pool_size=10)
            self.assertFalse(snap_fail["ok"])
            self.assertFalse(snap_fail["meets_min_pool_size"])
        finally:
            import gc
            gc.collect()
            try:
                db_path.unlink(missing_ok=True)
            except OSError:
                pass

    def test_item11_ui_boundary_note_present(self):
        html = Path(r"e:\lumo-trade\webui\templates\stock_analysis_home.html").read_text(encoding="utf-8")
        self.assertIn("turnoverGateBoundaryNote", html)
        self.assertIn("结论不互背书", html)


if __name__ == "__main__":
    unittest.main()
