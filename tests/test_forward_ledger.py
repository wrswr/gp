"""Unit tests for the minimal 1-table forward shadow prediction ledger."""
import sqlite3
import tempfile
import unittest
import pytest
import json
import pandas as pd
from pathlib import Path
from data_store.data_coverage_repo import payload_sha256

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
            batch_id TEXT PRIMARY KEY, dataset TEXT NOT NULL, code TEXT NOT NULL,
            frequency TEXT NOT NULL, source TEXT NOT NULL, adjustment_contract_json TEXT NOT NULL,
            adjustment_contract_id TEXT NOT NULL, adjustment_contract_status TEXT NOT NULL,
            requested_start TEXT, requested_end TEXT, received_at TEXT NOT NULL,
            observed_start TEXT, observed_end TEXT, row_count INTEGER NOT NULL,
            payload_sha256 TEXT NOT NULL, fetch_status TEXT NOT NULL, persist_status TEXT NOT NULL,
            error_category TEXT, recorded_at TEXT, provider_contract_version TEXT NOT NULL,
            provider_complete_through TEXT, provider_published_at TEXT, provider_payload_json TEXT
        );
        CREATE TABLE ohlcv_observation_bar (
            batch_id TEXT NOT NULL, ts TEXT NOT NULL,
            open REAL, high REAL, low REAL, close REAL, volume REAL, amount REAL
        );
        CREATE TABLE trade_calendar (cal_date TEXT PRIMARY KEY, is_open INTEGER NOT NULL);
        """
    )
    conn.executemany(
        "INSERT INTO trade_calendar VALUES (?,1)",
        [("20261125",), ("20261126",), ("20261130",)],
    )
    for code, bars in stocks_bars.items():
        for anchor in ("2026-11-25", "2026-11-30"):
            included = [b for b in bars if b[0] <= anchor]
            bid = f"qfq-{code}-{anchor}"
            params = {
                "adjustment_anchor_date": anchor,
                "included_completed_session": anchor,
                "frequency": "1d",
                "verification": "baostock-qfq-reconciled-v1",
                "adjustflag": "2",
                "amount_unit": "CNY",
                "volume_unit": "shares",
            }
            contract = {
                "source": "baostock", "provider": "baostock", "adjustment_mode": "qfq",
                "parameters": params, "basis_reference_status": "known",
                "basis_reference": f"front_adjusted_as_of_{anchor}",
            }
            frame = pd.DataFrame([
                {"timestamps": b[0], "open": b[1], "high": b[2], "low": b[3],
                 "close": b[4], "volume": b[5], "amount": b[6]}
                for b in included
            ])
            digest = payload_sha256(frame)
            received = "2026-11-25T15:00:00Z" if anchor.endswith("25") else "2026-11-29T16:00:00Z"
            conn.execute(
                """INSERT INTO ohlcv_observation_batch (
                    batch_id,dataset,code,frequency,source,adjustment_contract_json,
                    adjustment_contract_id,adjustment_contract_status,requested_start,requested_end,
                    received_at,observed_start,observed_end,row_count,payload_sha256,fetch_status,
                    persist_status,provider_contract_version
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (bid, "ohlcv", code, "1d", "baostock", json.dumps(contract),
                 f"contract-{code}-{anchor}", "known", included[0][0], anchor, received,
                 included[0][0], anchor, len(included), digest, "success", "raw_only",
                 "baostock-qfq-reconciled-v1"),
            )
            conn.executemany(
                "INSERT INTO ohlcv_observation_bar VALUES (?,?,?,?,?,?,?,?)",
                [(bid, *b) for b in included],
            )
            # Same-day unadjusted anchor is an independent raw observation.
            raw_bid = f"raw-{code}-{anchor}"
            raw_contract = {
                "source": "baostock", "provider": "baostock", "adjustment_mode": "raw",
                "parameters": {"frequency": "1d", "volume_unit": "shares", "amount_unit": "CNY"},
                "basis_reference_status": "known", "basis_reference": "unadjusted",
            }
            raw_bar = next(b for b in included if b[0] == anchor)
            raw_frame = pd.DataFrame([{
                "timestamps": raw_bar[0], "open": raw_bar[1], "high": raw_bar[2],
                "low": raw_bar[3], "close": raw_bar[4], "volume": raw_bar[5], "amount": raw_bar[6],
            }])
            conn.execute(
                """INSERT INTO ohlcv_observation_batch (
                    batch_id,dataset,code,frequency,source,adjustment_contract_json,
                    adjustment_contract_id,adjustment_contract_status,requested_start,requested_end,
                    received_at,observed_start,observed_end,row_count,payload_sha256,fetch_status,
                    persist_status,provider_contract_version
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (raw_bid, "ohlcv", code, "1d", "baostock", json.dumps(raw_contract),
                 f"raw-contract-{code}-{anchor}", "known", anchor, anchor,
                 "2026-11-25T14:59:00Z" if anchor.endswith("25") else "2026-11-29T15:59:00Z",
                 anchor, anchor, 1, payload_sha256(raw_frame), "success", "raw_only",
                 "baostock-daily-raw-v1"),
            )
            conn.execute("INSERT INTO ohlcv_observation_bar VALUES (?,?,?,?,?,?,?,?)", (raw_bid, *raw_bar))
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
        bars.append((day, o, h, l, c, 1000000.0, 120000000.0))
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
            r2 = record_forward_snapshot(db, signal_date="2026-11-25", now_iso="2026-11-25T15:45:00Z")
            self.assertEqual(r2["inserted"], 0)

            # Backfill matured outcomes
            bf = backfill_matured_outcomes(db, now_iso="2026-11-30T00:00:00Z")
            self.assertEqual(bf["matured"], 12)
            bf_retry = backfill_matured_outcomes(db, now_iso="2026-11-30T00:00:00Z")
            self.assertEqual(bf_retry["matured"], 0)
            self.assertEqual(bf_retry["checked"], 0)

            summary = get_ledger_summary(db)
            self.assertEqual(summary["signal_days"], 1)
            self.assertEqual(summary["filled_rows"], 12)
            self.assertEqual(summary["pending_rows"], 0)
            self.assertEqual(summary["m1_top10_matured"]["n"], 6)
            self.assertIsNotNone(summary["m1_top10_matured"]["mean_y2_pct"])
            self.assertEqual(summary["promotion_status"], "shadow_only_not_admitted")

            conn = sqlite3.connect(str(db))
            row = conn.execute(
                """SELECT input_batch_id,input_adjustment_anchor_date,input_payload_sha256,
                          input_anchor_ref_json,outcome_batch_id,outcome_adjustment_anchor_date,
                          outcome_payload_sha256,outcome_anchor_ref_json
                   FROM forward_prediction_ledger WHERE code='600000' AND model_id='M1_3f'"""
            ).fetchone()
            conn.close()
            self.assertEqual(row[1], "2026-11-25")
            self.assertEqual(row[5], "2026-11-30")
            self.assertTrue(row[0] and row[2] and row[3])
            self.assertTrue(row[4] and row[6] and row[7])

    def test_limit_up_skip_and_limit_down_defer_exit(self):
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "test_limits.sqlite"
            stocks = {f"00000{i}": _make_series(10.0, n_days=30, drift=0.001) for i in range(5)}
            # Stock 000000: T+1 (idx 25) is one-word limit-up -> must skip
            prev_c = stocks["000000"][24][4]
            lim_up = round(prev_c * 1.10, 4)
            stocks["000000"][25] = ("2026-11-26", lim_up, lim_up, lim_up, lim_up, 500000.0, 60000000.0)

            # Stock 000001: T+3 (idx 27) is one-word limit-down -> must defer exit to T+4 (idx 28)
            c26 = stocks["000001"][26][4]
            lim_dn = round(c26 * 0.90, 4)
            stocks["000001"][27] = ("2026-11-28", lim_dn, lim_dn, lim_dn, lim_dn, 500000.0, 60000000.0)
            stocks["000001"][28] = ("2026-11-29", lim_dn, lim_dn * 1.02, lim_dn * 0.98, lim_dn * 1.01, 800000.0, 70000000.0)

            _seed_qfq_db(db, stocks)
            record_forward_snapshot(db, signal_date="2026-11-25", now_iso="2026-11-25T15:30:00Z")
            backfill_matured_outcomes(db, now_iso="2026-11-30T00:00:00Z")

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
            record_forward_snapshot(db, signal_date="2026-11-30", now_iso="2026-11-30T15:30:00Z")

            # The fixture has prices and ranks, but no financial/unlock evidence.
            res = evaluate_holding_rebalance(
                ["600005", "600000", "000999"], db_path=db,
                as_of_date="2026-11-30", observation_cutoff_at="2026-11-30T15:45:00Z",
            )
            self.assertTrue(res["ok"])
            by_code = {it["code"]: it for it in res["items"]}
            self.assertEqual(by_code["600005"]["action"], "missing_data")
            self.assertIsNotNone(by_code["600005"]["m1_rank_pct"])
            self.assertEqual(by_code["600000"]["action"], "missing_data")
            self.assertTrue(any("< 50%" in t for t in by_code["600000"]["triggers"]))
            self.assertEqual(by_code["000999"]["action"], "missing_data")


if __name__ == "__main__":
    unittest.main()


def _clone_observation_batch(conn, source_batch_id: str, new_batch_id: str, received_at: str) -> None:
    columns = [str(row[1]) for row in conn.execute("PRAGMA table_info(ohlcv_observation_batch)")]
    source = dict(conn.execute(
        "SELECT * FROM ohlcv_observation_batch WHERE batch_id=?", (source_batch_id,)
    ).fetchone())
    source["batch_id"] = new_batch_id
    source["received_at"] = received_at
    conn.execute(
        f"INSERT INTO ohlcv_observation_batch ({','.join(columns)}) VALUES ({','.join('?' for _ in columns)})",
        [source[column] for column in columns],
    )
    bars = conn.execute(
        "SELECT ts,open,high,low,close,volume,amount FROM ohlcv_observation_bar WHERE batch_id=?",
        (source_batch_id,),
    ).fetchall()
    conn.executemany(
        "INSERT INTO ohlcv_observation_bar VALUES (?,?,?,?,?,?,?,?)",
        [(new_batch_id, *tuple(bar)) for bar in bars],
    )


def test_verified_raw_only_uses_one_batch_and_cutoff_survives_late_anchor_rows():
    from analysis.forward_ledger import _load_latest_verified_qfq
    from analysis.mine_sweeper import _load_recent_bars

    with tempfile.TemporaryDirectory() as td:
        db = Path(td) / "pit_raw_only.sqlite"
        _seed_qfq_db(db, {"600460": _make_series(10.0, n_days=30)})
        conn = sqlite3.connect(str(db))
        conn.row_factory = sqlite3.Row
        before, before_refs = _load_latest_verified_qfq(
            conn, min_bars=20, codes_filter={"600460"},
            observation_cutoff_at="2026-11-25T15:30:00Z", max_bar_date="2026-11-25",
            return_refs=True,
        )
        assert len(before["600460"]) == 25
        assert before_refs["600460"]["batch_id"] == "qfq-600460-2026-11-25"

        # More than the old 20-row query limit arrives after the frozen cutoff.
        raw_id = "raw-600460-2026-11-25"
        for index in range(25):
            _clone_observation_batch(
                conn, raw_id, f"late-raw-{index:02d}", "2026-11-26T00:00:00Z"
            )
        conn.commit()
        after, after_refs = _load_latest_verified_qfq(
            conn, min_bars=20, codes_filter={"600460"},
            observation_cutoff_at="2026-11-25T15:30:00Z", max_bar_date="2026-11-25",
            return_refs=True,
        )
        assert after_refs["600460"]["anchor_ref"] == before_refs["600460"]["anchor_ref"]
        assert len(after["600460"]) == 25

        mine_bars = _load_recent_bars(
            conn, "600460", as_of_date="2026-11-25",
            observation_cutoff_at="2026-11-25T15:30:00Z",
        )
        assert len(mine_bars) == 20
        assert {bar["_source_batch_id"] for bar in mine_bars} == {"qfq-600460-2026-11-25"}
        assert all(bar["volume"] is not None and bar["amount"] is not None for bar in mine_bars)
        conn.close()


def test_same_day_qfq_versions_select_one_frozen_batch_and_cross_anchor_cannot_predict():
    from analysis.forward_ledger import _load_latest_verified_qfq

    with tempfile.TemporaryDirectory() as td:
        db = Path(td) / "pit_versions.sqlite"
        stocks = {f"60000{i}": _make_series(10.0 + i, n_days=30) for i in range(6)}
        _seed_qfq_db(db, stocks)
        conn = sqlite3.connect(str(db))
        conn.row_factory = sqlite3.Row
        _clone_observation_batch(
            conn, "qfq-600000-2026-11-25", "qfq-600000-2026-11-25-revision",
            "2026-11-25T15:10:00Z",
        )
        conn.commit()
        series, refs = _load_latest_verified_qfq(
            conn, min_bars=20, codes_filter={"600000"},
            observation_cutoff_at="2026-11-25T15:30:00Z", max_bar_date="2026-11-25",
            return_refs=True,
        )
        assert len(series["600000"]) == 25
        assert refs["600000"]["batch_id"] == "qfq-600000-2026-11-25-revision"
        conn.close()

        # A day with no same-day QFQ anchor must not reuse the prior session as
        # if it were a prediction for the requested date.
        result = record_forward_snapshot(
            db, signal_date="2026-11-26", now_iso="2026-11-26T15:30:00Z"
        )
        assert result["ok"] is False
        assert result["reason"].startswith("insufficient_cross_section")


def test_missing_volume_or_amount_and_corrupt_raw_payload_are_rejected():
    from analysis.forward_ledger import _load_latest_verified_qfq

    for missing_column in ("volume", "amount"):
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / f"missing_{missing_column}.sqlite"
            _seed_qfq_db(db, {"600460": _make_series(10.0, n_days=30)})
            conn = sqlite3.connect(str(db))
            conn.execute(
                f"UPDATE ohlcv_observation_bar SET {missing_column}=NULL WHERE batch_id=? AND ts='2026-11-10'",
                ("qfq-600460-2026-11-25",),
            )
            conn.commit()
            conn.row_factory = sqlite3.Row
            series = _load_latest_verified_qfq(
                conn, min_bars=20, codes_filter={"600460"},
                observation_cutoff_at="2026-11-25T15:30:00Z", max_bar_date="2026-11-25",
            )
            assert "600460" not in series
            conn.close()

    with tempfile.TemporaryDirectory() as td:
        db = Path(td) / "corrupt_raw.sqlite"
        _seed_qfq_db(db, {"600460": _make_series(10.0, n_days=30)})
        conn = sqlite3.connect(str(db))
        conn.execute(
            "UPDATE ohlcv_observation_bar SET close=close+1 WHERE batch_id=?",
            ("raw-600460-2026-11-25",),
        )
        conn.commit()
        conn.row_factory = sqlite3.Row
        series = _load_latest_verified_qfq(
            conn, min_bars=20, codes_filter={"600460"},
            observation_cutoff_at="2026-11-25T15:30:00Z", max_bar_date="2026-11-25",
        )
        assert "600460" not in series
        conn.close()


def test_legacy_pending_ledger_without_frozen_input_refs_stays_pending():
    with tempfile.TemporaryDirectory() as td:
        db = Path(td) / "legacy_pending.sqlite"
        _seed_qfq_db(db, {"600460": _make_series(10.0, n_days=30)})
        ensure_ledger_schema(db)
        conn = sqlite3.connect(str(db))
        conn.execute(
            """INSERT INTO forward_prediction_ledger (
                   signal_date,code,model_id,model_version,generated_at,anchor_close,
                   raw_score,top10_flag,fill_status
               ) VALUES ('2026-11-25','600460','M1_3f','legacy',
                         '2026-11-25T15:30:00Z',10.0,0.0,0,'pending')"""
        )
        conn.commit()
        conn.close()
        result = backfill_matured_outcomes(db, now_iso="2026-11-30T00:00:00Z")
        assert result["matured"] == 0
        assert result["skipped_unverifiable_input"] == 1
        conn = sqlite3.connect(str(db))
        status = conn.execute("SELECT fill_status FROM forward_prediction_ledger").fetchone()[0]
        conn.close()
        assert status == "pending"


def test_same_cutoff_frozen_pool_is_complete_atomic_and_retry_idempotent():
    from analysis import forward_ledger as ledger

    with tempfile.TemporaryDirectory() as td:
        db = Path(td) / "frozen_cohort.sqlite"
        stocks = {f"60000{i}": _make_series(10.0 + i, n_days=30, drift=0.001 * (i + 1))
                  for i in range(6)}
        _seed_qfq_db(db, stocks)
        codes = sorted(stocks)
        first = ledger.record_forward_snapshot(
            db, signal_date="2026-11-25", now_iso="2026-11-25T15:35:00Z",
            observation_cutoff_at="2026-11-25T15:30:00Z",
            expected_codes=codes, require_complete_cohort=True,
        )
        assert first["ok"] is True
        assert first["inserted"] == 12
        assert first["pool_member_count"] == 6
        assert first["observation_cutoff_at"] == "2026-11-25T15:30:00Z"

        conn = sqlite3.connect(db)
        conn.row_factory = sqlite3.Row
        rows = conn.execute("""SELECT model_id,COUNT(*) n,COUNT(DISTINCT pool_snapshot_id) pools,
            COUNT(DISTINCT observation_cutoff_at) cuts,COUNT(DISTINCT pool_member_count) members
            FROM forward_prediction_ledger GROUP BY model_id""").fetchall()
        assert all(row["n"] == 6 and row["pools"] == row["cuts"] == row["members"] == 1
                   for row in rows)
        cohort, reason = ledger.read_verified_m1_cohort(
            conn, "2026-11-25", "2026-11-25T15:45:00Z",
        )
        assert reason is None
        assert set(cohort) == set(codes)
        conn.close()

        retry = ledger.record_forward_snapshot(
            db, signal_date="2026-11-25", now_iso="2026-11-25T15:45:00Z",
            observation_cutoff_at="2026-11-25T15:30:00Z",
            expected_codes=codes, require_complete_cohort=True,
        )
        assert retry["ok"] is True and retry["idempotent"] is True
        assert retry["inserted"] == 0


def test_frozen_pool_missing_member_or_intraday_cutoff_never_writes_partial_cohort():
    from analysis import forward_ledger as ledger

    with tempfile.TemporaryDirectory() as td:
        db = Path(td) / "incomplete_cohort.sqlite"
        stocks = {f"60000{i}": _make_series(10.0 + i, n_days=30) for i in range(6)}
        _seed_qfq_db(db, stocks)
        missing = ledger.record_forward_snapshot(
            db, signal_date="2026-11-25", now_iso="2026-11-25T15:35:00Z",
            observation_cutoff_at="2026-11-25T15:30:00Z",
            expected_codes=sorted([*stocks, "600999"]), require_complete_cohort=True,
        )
        assert missing["ok"] is False
        assert missing["reason"] == "frozen_pool_qfq_target_day_missing"
        assert missing["missing_codes"] == ["600999"]
        conn = sqlite3.connect(db)
        assert conn.execute("SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name='forward_prediction_ledger'").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM forward_prediction_ledger").fetchone()[0] == 0
        conn.close()

        intraday = ledger.record_forward_snapshot(
            db, signal_date="2026-11-25", now_iso="2026-11-25T07:00:00Z",
            observation_cutoff_at="2026-11-25T07:00:00Z",
            expected_codes=sorted(stocks), require_complete_cohort=True,
        )
        assert intraday["ok"] is False
        assert intraday["reason"] == "after_close_cutoff_not_reached"
        conn = sqlite3.connect(db)
        assert conn.execute("SELECT COUNT(*) FROM forward_prediction_ledger").fetchone()[0] == 0
        conn.close()


def test_forward_preflight_rejects_prior_session_qfq_as_missing_target_day(tmp_path):
    import json
    from scripts.preflight_forward_ledger_cohort import preflight
    from analysis import forward_ledger as ledger

    db = tmp_path / "prior_session_only.sqlite"
    _seed_qfq_db(db, {"600000": _make_series(10.0, n_days=30)})
    roster = tmp_path / "roster.json"
    roster.write_text(json.dumps({"roster": [{"ts_code": "600000.SH"}]}), encoding="utf-8")
    check = preflight(str(db), str(roster), "2026-11-26", "2026-11-26T15:30:00Z")
    assert check["status"] == "qfq_incomplete"
    assert check["configured_count"] == 1
    assert check["verified_qfq_count"] == 0
    assert check["missing_codes"] == ["600000"]

    record = ledger.record_forward_snapshot(
        db, signal_date="2026-11-26", now_iso="2026-11-26T15:35:00Z",
        observation_cutoff_at="2026-11-26T15:30:00Z",
        expected_codes=["600000"], require_complete_cohort=True,
    )
    assert record["ok"] is False
    assert record["reason"] == "frozen_pool_qfq_target_day_missing"
    assert record["missing_codes"] == ["600000"]
    with sqlite3.connect(db) as conn:
        assert conn.execute("SELECT COUNT(*) FROM forward_prediction_ledger").fetchone()[0] == 0


def test_sqlite_busy_atomic_cohort_write_is_retryable_and_leaves_no_partial_rows(tmp_path, monkeypatch):
    from analysis import forward_ledger as ledger

    db = tmp_path / "busy_cohort.sqlite"
    _seed_qfq_db(db, {f"60000{i}": _make_series(10.0 + i, n_days=30) for i in range(5)})
    original_connect = ledger._connect

    class BusyConnection:
        def __init__(self, wrapped):
            self._wrapped = wrapped

        def __getattr__(self, name):
            return getattr(self._wrapped, name)

        def execute(self, sql, *args, **kwargs):
            if str(sql).strip().upper() == "BEGIN IMMEDIATE":
                raise sqlite3.OperationalError("database is locked")
            return self._wrapped.execute(sql, *args, **kwargs)

    monkeypatch.setattr(ledger, "_connect", lambda path: BusyConnection(original_connect(path)))
    failed = ledger.record_forward_snapshot(
        db, signal_date="2026-11-25", now_iso="2026-11-25T15:35:00Z",
        observation_cutoff_at="2026-11-25T15:30:00Z",
        expected_codes=[f"60000{i}" for i in range(5)], require_complete_cohort=True,
    )
    assert failed["ok"] is False
    assert failed["reason"] == "forward_cohort_sqlite_busy"
    assert failed["retryable"] is True
    assert failed["inserted"] == 0
    with sqlite3.connect(db) as conn:
        assert conn.execute("SELECT COUNT(*) FROM forward_prediction_ledger").fetchone()[0] == 0

@pytest.mark.parametrize("case", ["legacy", "single", "bad_rank", "valid", "partial", "legacy_redline"])
def test_holding_full_cohort_readonly(tmp_path, monkeypatch, case):
    # Synthetic isolated ledger; no production data or network.
    from analysis import forward_ledger as ledger
    import analysis.mine_sweeper as mines
    db = tmp_path / "holding.sqlite"
    stocks = {f"60000{i}": _make_series(10.0+i, n_days=30, drift=.001*(i+1)) for i in range(6)}
    _seed_qfq_db(db, stocks)
    ledger.record_forward_snapshot(db, signal_date="2026-11-30", now_iso="2026-11-30T15:30:00Z")
    with sqlite3.connect(db) as conn:
        if case.startswith("legacy"):
            conn.execute("ALTER TABLE forward_prediction_ledger RENAME TO old_ledger")
            conn.execute("CREATE TABLE forward_prediction_ledger AS SELECT code,signal_date,model_id,model_version FROM old_ledger")
        elif case == "single":
            conn.execute("DELETE FROM forward_prediction_ledger WHERE model_id=? AND code != '600005'", (ledger.M1_MODEL_ID,))
        elif case == "bad_rank":
            conn.execute("UPDATE forward_prediction_ledger SET rank_percentile=99 WHERE model_id=? AND code='600005'", (ledger.M1_MODEL_ID,))
    def mine(*args, **kwargs):
        blocked = case == "legacy_redline"
        metrics = {"liquidity_evidence_status":"available", "avg_amount_20d_wan":8000,
                   "financial_evidence_status":"available", "pb":2, "news_evidence_status":"available",
                   "unlock_supply_status":"available", "unlock_window_scope":"source_all_future"}
        if case == "partial":
            metrics["financial_evidence_status"] = "unavailable"
        return {"blocked":blocked,"blocked_reasons":["已核排雷"] if blocked else [],
                "warning_reasons":[],"reasons":["已核排雷"] if blocked else [],"severity":"blocked" if blocked else "clean",
                "metrics":metrics}
    monkeypatch.setattr(mines, "evaluate_stock_mines", mine)
    # Isolate rank and holding decisions from price-risk heuristics in this test.
    import analysis.review_context as review_context
    monkeypatch.setattr(review_context, "build_review_context", lambda *a, **k: {
        "risk":35, "risk_factors":[], "short_heat":{"available":True,"block_recommendation":False}})
    calls = []
    original = ledger.read_verified_m1_cohort
    def read(*args):
        calls.append(1)
        return original(*args)
    monkeypatch.setattr(ledger, "read_verified_m1_cohort", read)
    before = db.read_bytes()
    result = ledger.evaluate_holding_rebalance(["600005"], db_path=db, as_of_date="2026-11-30",
                                               observation_cutoff_at="2026-11-30T15:45:00Z")
    assert len(calls) == 1
    assert db.read_bytes() == before
    item = result["items"][0]
    if case == "valid":
        assert item["action"] == "hold" and item["m1_rank_pct"] is not None
    elif case == "partial":
        assert item["action"] == "missing_data" and item["m1_rank_pct"] is not None
        assert item["risk_evidence"]["missing"] == ["financial"]
    elif case == "legacy_redline":
        assert item["action"] == "rebalance" and item["mine_blocked"] and item["m1_rank_pct"] is None
    else:
        assert item["action"] == "missing_data" and item["m1_rank_pct"] is None

def test_tencent_range_contract_with_tushare_daily_evidence():
    from analysis.forward_ledger import _verified_qfq_contract
    day = "2026-12-16"
    version = "tencent-qfq-range-same-day-raw-anchor-v1"
    stamp = day + "T19:00:00+08:00"
    params = dict(
        adjustment_anchor_date=day, included_completed_session=day, frequency="1d",
        verification=version, fq="qfq", current_review_only=True,
        provider_response_sha256="a"*64, raw_anchor_payload_sha256="b"*64,
        raw_anchor_batch_id="test-anchor", raw_anchor_price_match=True,
        raw_anchor_trade_date=day, raw_anchor_source_id="sina",
        raw_turnover_source_id="tushare", raw_turnover_received_at=stamp,
        raw_turnover_provider_contract_version="tushare-pro-daily-range-v1",
        raw_turnover_endpoint="https://api.tushare.pro/daily", raw_turnover_row_count=60,
        raw_turnover_observed_end=day, raw_turnover_response_sha256="c"*64,
        raw_turnover_payload_sha256="d"*64, volume_unit="shares", amount_unit="CNY",
        volume_source="tushare_daily_raw", amount_source="tushare_daily_raw")
    def check(**changes):
        contract = dict(source="tencent", provider="tencent", adjustment_mode="qfq",
                        basis_reference_status="known", basis_reference="front_adjusted_as_of_"+day,
                        parameters={**params, **changes})
        return _verified_qfq_contract(dict(source="tencent", provider_contract_version=version,
            received_at=stamp, row_count=60, adjustment_contract_json=json.dumps(contract)))
    assert check()[1] == day
    assert check(volume_unit="lots") is None
    assert check(raw_anchor_payload_sha256="") is None
    assert check(raw_turnover_received_at=day+"T20:00:00+08:00") is None
    assert check(raw_turnover_row_count=59) is None
