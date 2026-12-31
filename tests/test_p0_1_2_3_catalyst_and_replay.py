"""Acceptance tests for P0-1 (catalyst contract), P0-2 (replay isolation), and P0-3 (self-use 09:30 note)."""
from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from analysis.forecast_track_service import (
    _is_valid_frozen_track,
    _load_research_context,
    compute_composite_3d_forecast,
    ensure_frozen_forecast,
)
from analysis.overnight_catalyst_service import (
    CATALYST_SCHEMA_VERSION,
    parse_catalyst_payload_for_code,
)


def _sample_bars() -> list[dict]:
    dates = [
        "2026-12-14", "2026-12-15", "2026-12-16", "2026-12-17", "2026-12-18",
        "2026-12-21", "2026-12-22", "2026-12-23", "2026-12-24", "2026-12-25",
    ]
    bars = []
    price = 10.0
    for d in dates:
        bars.append({
            "date": d,
            "open": round(price, 2),
            "high": round(price * 1.02, 2),
            "low": round(price * 0.98, 2),
            "close": round(price * 1.01, 2),
            "volume": 100000.0,
        })
        price *= 1.01
    return bars


class TestP0Phase1(unittest.TestCase):
    def test_p0_1_unified_catalyst_contract_and_unknown_alert(self):
        # 1. Strong bullish match via canonical 'matches' field
        payload = {
            "schema_version": CATALYST_SCHEMA_VERSION,
            "matches": [
                {"code": "600699", "name": "均胜电子", "impact": "利好", "strength": "强"},
                {"code": "002466", "name": "天齐锂业", "impact": "利空", "strength": "中"},
            ],
        }
        r1 = parse_catalyst_payload_for_code(payload, "600699")
        self.assertEqual(r1["status"], "ok")
        self.assertAlmostEqual(r1["catalyst_boost"], 0.025)
        self.assertEqual(r1["catalyst_label"], "强利好")

        r2 = parse_catalyst_payload_for_code(payload, "002466")
        self.assertEqual(r2["status"], "ok")
        self.assertAlmostEqual(r2["catalyst_boost"], -0.015)
        self.assertEqual(r2["catalyst_label"], "利空")

        # 2. Missing contract field -> explicit unknown + warning (never silent ok)
        bad = parse_catalyst_payload_for_code({"unexpected": []}, "600699")
        self.assertEqual(bad["status"], "unknown")
        self.assertEqual(bad["warning"], "catalyst_payload_missing_matches_list")

        # 3. Step 2 decoupled catalyst event layer: catalyst never distorts technical target_1d/direction,
        # while explicitly surfacing matched vs scanned_none vs unverified state.
        bars = _sample_bars()
        fc_with = compute_composite_3d_forecast(
            bars,
            code="600699",
            research_ctx={
                "catalyst_status": "matched",
                "catalyst_boost": r1["catalyst_boost"],
                "catalyst_label": r1["catalyst_label"],
            },
        )
        fc_without = compute_composite_3d_forecast(
            bars,
            code="600699",
            research_ctx={"catalyst_status": "scanned_none", "catalyst_boost": 0.0, "catalyst_label": "已扫描确认无催化"},
        )
        self.assertEqual(fc_with["target_1d"], fc_without["target_1d"])
        self.assertEqual(fc_with["catalyst_event"]["state"], "matched")
        self.assertEqual(fc_without["catalyst_event"]["state"], "scanned_none")
        self.assertFalse(fc_with["catalyst_event"]["in_direction_formula"])

    def test_p0_2_historical_replay_no_future_leak_and_no_frozen_write(self):
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        conn.executescript(
            """
            CREATE TABLE stock_forecast_tracks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                code TEXT NOT NULL,
                anchor_date TEXT NOT NULL,
                created_at TEXT NOT NULL,
                source TEXT NOT NULL DEFAULT 'composite_review',
                direction TEXT NOT NULL,
                anchor_close REAL NOT NULL,
                target_1d REAL NOT NULL,
                target_2d REAL NOT NULL,
                target_3d REAL NOT NULL,
                support_price REAL,
                resistance_price REAL,
                summary TEXT,
                UNIQUE(code, anchor_date)
            );
            CREATE TABLE overnight_catalyst_cache (
                trade_date TEXT PRIMARY KEY,
                updated_at TEXT NOT NULL,
                news_count INTEGER NOT NULL DEFAULT 0,
                watchlist_count INTEGER NOT NULL DEFAULT 0,
                payload_json TEXT NOT NULL
            );
            CREATE TABLE external_windvane_history (
                trade_date TEXT PRIMARY KEY,
                a50_pct REAL,
                nasdaq_pct REAL,
                extreme_warning INTEGER,
                signal TEXT
            );
            CREATE TABLE market_daily (
                ts_code TEXT,
                trade_date TEXT,
                amount REAL
            );
            """
        )
        # Insert a FUTURE catalyst (2026-12-28) and FUTURE windvane (2026-12-28)
        conn.execute(
            "INSERT INTO overnight_catalyst_cache VALUES (?, ?, 5, 1, ?)",
            ("2026-12-28", "2026-12-28 09:00:00", json.dumps({
                "schema_version": CATALYST_SCHEMA_VERSION,
                "matches": [{"code": "600699", "impact": "利好", "strength": "强"}],
            })),
        )
        conn.execute(
            "INSERT INTO external_windvane_history VALUES (?, ?, ?, ?, ?)",
            ("2026-12-28", 2.5, 1.5, 0, "偏暖"),
        )
        conn.commit()

        # Historical replay on 2026-12-22 MUST NOT see 2026-12-28 catalyst/windvane
        ctx_hist = _load_research_context(conn, "600699", "2026-12-22", historical_replay=True)
        self.assertEqual(ctx_hist["catalyst_boost"], 0.0)
        self.assertEqual(ctx_hist["catalyst_status"], "missing")
        self.assertEqual(ctx_hist["external_boost"], 0.0)
        self.assertEqual(ctx_hist["external_label"], "历史缺失")

        # ensure_frozen_forecast on historical anchor 2026-12-22 (with subsequent bars) MUST NOT insert into DB
        bars = _sample_bars()
        res = ensure_frozen_forecast(conn, "600699", bars, "2026-12-22")
        self.assertIsNotNone(res)
        self.assertEqual(res["source"], "backfill_replay")
        self.assertEqual(res["record_kind"], "replay")
        self.assertFalse(res["is_valid_frozen"])
        cnt = conn.execute("SELECT COUNT(*) FROM stock_forecast_tracks").fetchone()[0]
        self.assertEqual(cnt, 0)
        conn.close()

    def test_p0_2_and_p0_3_valid_frozen_window_boundary(self):
        # 2026-12-25 (Fri) -> next open session is 2026-12-28 (Mon) 09:30
        self.assertTrue(_is_valid_frozen_track({
            "source": "composite_review",
            "anchor_date": "2026-12-25",
            "created_at": "2026-12-25 17:02:14",
        }))
        # Self-use overnight window before next open 09:30 -> valid
        self.assertTrue(_is_valid_frozen_track({
            "source": "composite_review",
            "anchor_date": "2026-12-25",
            "created_at": "2026-12-28 09:12:35",
        }))
        # After next open 09:30 -> contaminated backfill -> rejected from hit-rate denominator
        self.assertFalse(_is_valid_frozen_track({
            "source": "composite_review",
            "anchor_date": "2026-12-25",
            "created_at": "2026-12-28 09:35:00",
        }))
        self.assertFalse(_is_valid_frozen_track({
            "source": "backfill_replay",
            "anchor_date": "2026-12-25",
            "created_at": "2026-12-25 17:02:14",
        }))


if __name__ == "__main__":
    unittest.main()
