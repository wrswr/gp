"""Unit tests for the minimal 1-table forward shadow prediction ledger."""
import sqlite3
import tempfile
import unittest
from pathlib import Path

from analysis.forward_ledger import (
    backfill_matured_outcomes,
    ensure_ledger_schema,
    evaluate_holding_rebalance,
    get_ledger_summary,
    record_forward_snapshot,
)


def _seed_qfq_db(db_path: Path, stocks_bars: dict[str, list[tuple]]) -> None:
    conn = sqlite3.connect(str(db_path))
    conn.executescript(
        """
        CREATE TABLE ohlcv_observation_batch (
            batch_id TEXT PRIMARY KEY,
            code TEXT NOT NULL,
            frequency TEXT NOT NULL,
            adjustment_contract_status TEXT NOT NULL,
            provider_contract_version TEXT NOT NULL,
            row_count INTEGER NOT NULL,
            received_at TEXT NOT NULL
        );
        CREATE TABLE ohlcv_observation_bar (
            batch_id TEXT NOT NULL,
            ts TEXT NOT NULL,
            open REAL, high REAL, low REAL, close REAL, volume REAL
        );
        """
    )
    for code, bars in stocks_bars.items():
        bid = f"batch-{code}"
        conn.execute(
            "INSERT INTO ohlcv_observation_batch VALUES (?, ?, '1d', 'known', 'baostock-qfq-reconciled-v1', ?, '2026-12-13T00:00:00Z')",
            (bid, code, len(bars)),
        )
        conn.executemany(
            "INSERT INTO ohlcv_observation_bar VALUES (?, ?, ?, ?, ?, ?, ?)",
            [(bid, *b) for b in bars],
        )
    conn.commit()
    conn.close()


def _make_series(base_price: float, n_days: int = 30, drift: float = 0.004):
    bars = []
    p = base_price
    for i in range(n_days):
        day = f"2026-11-{i + 1:02d}" if i < 30 else f"2026-12-{i - 29:02d}"
        o = round(p, 4)
        c = round(p * (1.0 + drift), 4)
        h = round(max(o, c) * 1.01, 4)
        l = round(min(o, c) * 0.99, 4)
        bars.append((day, o, h, l, c, 1000000.0))
        p = c
    return bars


class ForwardLedgerTests(unittest.TestCase):
    def test_idempotent_append_only_and_maturity_backfill(self):
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "test.sqlite"
            stocks = {f"60000{i}": _make_series(10.0 + i, n_days=30, drift=0.002 * (i + 1)) for i in range(6)}
            _seed_qfq_db(db, stocks)

            # Record on day 25 (index 24 -> 2026-11-25) when T+3 (2026-11-28) already exists in DB
            r1 = record_forward_snapshot(db, signal_date="2026-11-25", now_iso="2026-11-25T15:30:00Z")
            self.assertTrue(r1["ok"])
            self.assertEqual(r1["inserted"], 12)  # 6 stocks x 2 models (B0 + M1_3f)

            # Re-running same signal_date MUST insert 0 and never overwrite generated_at
            r2 = record_forward_snapshot(db, signal_date="2026-11-25", now_iso="2026-11-25T16:00:00Z")
            self.assertEqual(r2["inserted"], 0)

            # Backfill matured outcomes
            bf = backfill_matured_outcomes(db, now_iso="2026-11-29T00:00:00Z")
            self.assertEqual(bf["matured"], 12)

            summary = get_ledger_summary(db)
            self.assertEqual(summary["signal_days"], 1)
            self.assertEqual(summary["filled_rows"], 12)
            self.assertEqual(summary["pending_rows"], 0)
            self.assertEqual(summary["m1_top10_matured"]["n"], 6)
            self.assertIsNotNone(summary["m1_top10_matured"]["mean_y2_pct"])
            self.assertEqual(summary["promotion_status"], "shadow_only_not_admitted")

    def test_limit_up_skip_and_limit_down_defer_exit(self):
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "test_limits.sqlite"
            stocks = {f"00000{i}": _make_series(10.0, n_days=30, drift=0.001) for i in range(5)}
            # Stock 000000: T+1 (idx 25) is one-word limit-up -> must skip
            prev_c = stocks["000000"][24][4]
            lim_up = round(prev_c * 1.10, 4)
            stocks["000000"][25] = ("2026-11-26", lim_up, lim_up, lim_up, lim_up, 500000.0)

            # Stock 000001: T+3 (idx 27) is one-word limit-down -> must defer exit to T+4 (idx 28)
            c26 = stocks["000001"][26][4]
            lim_dn = round(c26 * 0.90, 4)
            stocks["000001"][27] = ("2026-11-28", lim_dn, lim_dn, lim_dn, lim_dn, 500000.0)
            stocks["000001"][28] = ("2026-11-29", lim_dn, lim_dn * 1.02, lim_dn * 0.98, lim_dn * 1.01, 800000.0)

            _seed_qfq_db(db, stocks)
            record_forward_snapshot(db, signal_date="2026-11-25")
            backfill_matured_outcomes(db)

            conn = sqlite3.connect(str(db))
            s0 = conn.execute(
                "SELECT fill_status, y2_gross FROM forward_prediction_ledger WHERE code='000000' AND model_id='M1_3f'"
            ).fetchone()
            s1 = conn.execute(
                "SELECT fill_status, exit_date, exit_delay_days, y2_gross FROM forward_prediction_ledger WHERE code='000001' AND model_id='M1_3f'"
            ).fetchone()
            conn.close()

            self.assertEqual(s0[0], "skipped_limit_up")
            self.assertIsNone(s0[1])
            self.assertEqual(s1[0], "filled")
            self.assertEqual(s1[1], "2026-11-29")
            self.assertEqual(s1[2], 1)
            self.assertIsNotNone(s1[3])

    def test_holding_rebalance_check_hold_rebalance_and_missing(self):
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "test_rebalance.sqlite"
            stocks = {f"60000{i}": _make_series(10.0 + i, n_days=30, drift=0.001 * (i + 1)) for i in range(6)}
            _seed_qfq_db(db, stocks)
            record_forward_snapshot(db, signal_date="2026-11-30")

            # Check top stock (600005, rank > 50%, gentle drift -> hold), bottom stock (600000, rank < 50% -> rebalance), and missing stock (000999 -> missing_data)
            res = evaluate_holding_rebalance(["600005", "600000", "000999"], db_path=db)
            self.assertTrue(res["ok"])
            by_code = {it["code"]: it for it in res["items"]}
            self.assertEqual(by_code["600005"]["action"], "hold")
            self.assertEqual(by_code["600000"]["action"], "rebalance")
            self.assertTrue(any("< 50%" in t for t in by_code["600000"]["triggers"]))
            self.assertEqual(by_code["000999"]["action"], "missing_data")


if __name__ == "__main__":
    unittest.main()
