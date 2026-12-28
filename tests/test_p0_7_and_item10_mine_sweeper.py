"""Acceptance tests for P0-7 (strict PIT mine-sweeper) and Item 10 (unknown third state + RAW face-value price)."""
from __future__ import annotations

import sqlite3
import tempfile
import unittest
from pathlib import Path

from analysis.mine_sweeper import evaluate_stock_mines


def _make_temp_db() -> Path:
    tmp = tempfile.NamedTemporaryFile(suffix=".sqlite", delete=False)
    tmp.close()
    p = Path(tmp.name)
    conn = sqlite3.connect(str(p))
    conn.executescript(
        """
        CREATE TABLE stock_blacklist (
            code TEXT PRIMARY KEY,
            name TEXT NOT NULL DEFAULT '',
            reason TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE TABLE ohlcv (
            code TEXT,
            frequency TEXT,
            ts TEXT,
            close REAL,
            volume REAL,
            amount REAL
        );
        CREATE TABLE market_daily (
            ts_code TEXT,
            trade_date TEXT,
            close REAL,
            vol REAL,
            amount REAL
        );
        CREATE TABLE daily_basic (
            ts_code TEXT,
            trade_date TEXT,
            pe_ttm REAL,
            pb REAL,
            received_at TEXT
        );
        CREATE TABLE stock_related_news (
            code TEXT,
            title TEXT,
            published_at TEXT
        );
        CREATE TABLE market_flow_daily (
            ts_code TEXT,
            name TEXT
        );
        """
    )
    # Current name in market_flow_daily is ST (e.g., became ST in Dec 2026)
    conn.execute("INSERT INTO market_flow_daily VALUES ('600999.SH', '*ST测试')")
    # Blacklist added TODAY (2026-12-28)
    conn.execute("INSERT INTO stock_blacklist VALUES ('600999', '*ST测试', '今日拉黑', '2026-12-28T10:00:00+08:00')")
    # Latest ohlcv rows (2026-12-28)
    for i in range(20):
        conn.execute("INSERT INTO ohlcv VALUES ('600999', '1d', ?, 1.50, 100000, 80000000)", (f"2026-12-{i+1:02d}",))
    # Unadjusted RAW close in market_daily is 5.20 (while QFQ bar passed might be 2.40 due to dividends!)
    conn.execute("INSERT INTO market_daily VALUES ('600888.SH', '20261225', 5.20, 100000, 80000000)")
    conn.execute("INSERT INTO daily_basic VALUES ('600888.SH', '20261225', 12.5, 1.8, '2026-12-25T17:00:00+08:00')")
    conn.commit()
    conn.close()
    return p


class TestP07AndItem10(unittest.TestCase):
    def setUp(self):
        self.db_path = _make_temp_db()

    def tearDown(self):
        try:
            self.db_path.unlink(missing_ok=True)
        except Exception:
            pass

    def test_p0_7_rejects_malformed_as_of_date(self):
        with self.assertRaises(ValueError):
            evaluate_stock_mines("600999", db_path=self.db_path, as_of_date="not-a-date")

    def test_p0_7_blacklist_and_st_do_not_leak_retroactively_into_history(self):
        # Historical date 2026-12-15 (BEFORE blacklist 2026-12-28 and BEFORE becoming *ST)
        res = evaluate_stock_mines(
            "600999",
            db_path=self.db_path,
            as_of_date="2026-12-15",
            observation_cutoff_at="2026-12-15T17:00:00+08:00",
        )
        # Must NOT trigger manual_blacklist from 2026-12-28
        self.assertNotIn("manual_blacklist", res["flags"])
        # Must NOT trigger st_or_delisting from current name table
        self.assertNotIn("st_or_delisting", res["flags"])
        # Must NOT fall back to non-PIT ohlcv table -> price unavailable -> severity='unknown', admissible=False
        self.assertEqual(res["metrics"]["price_evidence_status"], "unavailable")
        self.assertEqual(res["severity"], "unknown")
        self.assertFalse(res["admissible"])

    def test_p0_7_blacklist_applies_on_or_after_created_at(self):
        res = evaluate_stock_mines(
            "600999",
            db_path=self.db_path,
            as_of_date="2026-12-28",
            observation_cutoff_at="2026-12-28T15:30:00+08:00",
        )
        self.assertIn("manual_blacklist", res["flags"])
        self.assertTrue(res["blocked"])
        self.assertFalse(res["admissible"])

    def test_item10_raw_price_prevents_qfq_false_kill(self):
        # High-dividend stock: QFQ close is 2.40 (< 3.00), but RAW market_daily close is 5.20 (>= 3.00)
        bars = [
            {"date": f"2026-12-{i+1:02d}", "close": 2.40, "volume": 100000, "amount": 80_000_000}
            for i in range(25)
        ]
        res = evaluate_stock_mines("600888", bars=bars, name="高分红测试", db_path=self.db_path)
        self.assertEqual(res["metrics"]["face_value_price"], 5.20)
        self.assertEqual(res["metrics"]["face_value_price_basis"], "raw_market_daily")
        self.assertNotIn("low_price_lt_3", res["flags"])
        self.assertFalse(res["blocked"])
        self.assertTrue(res["admissible"])


if __name__ == "__main__":
    unittest.main()
